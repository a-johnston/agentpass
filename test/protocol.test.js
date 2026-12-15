import test from 'node:test';
import assert from 'node:assert/strict';
import { decodeLink, inspectInvite, invitationLink, newSession, records, serverOrigin, uploadFile } from '../web/protocol.js';

const origin = 'https://page.example';
const token = '-'.repeat(22);
const encode = text => Buffer.from(text).toString('base64url');
const invite = '#i.' + token;

test('short invites for local, HTTPS, and separately hosted pages', () => {
  assert.deepEqual(decodeLink(invite, origin), { backend: origin, invite: token });
  assert.deepEqual(decodeLink(`${invite}.${encode('api.example')}`, origin), { backend: 'https://api.example', invite: token });
  const backend = 'http://127.0.0.1:8092';
  assert.equal(decodeLink(`${invite}.${encode(backend)}`, origin).backend, backend);
  const old = '#' + encode(JSON.stringify([1, backend, token + 'x'.repeat(21)]));
  assert.equal(decodeLink(old, origin).backend, backend);
});

test('builder preserves the Pages path, drops query strings and produces existing compact links', () => {
  const page = origin + '/agentpass/';
  assert.equal(invitationLink(origin + '/', token, page + '?tracking=1'), page + invite);
  assert.equal(invitationLink('https://API.example:443/', token, page), page + invite + '.' + encode('api.example'));
  for (const backend of [origin, 'http://127.0.0.1:8092', 'https://api.example:1234']) {
    const url = new URL(invitationLink(backend, token, page));
    assert.deepEqual(decodeLink(url.hash, origin), { backend, invite: token });
  }
  for (const bad of ['short', '#i.' + token, token + token, 'x'.repeat(43)]) {
    assert.throws(() => invitationLink(origin, bad, page));
  }
});

test('server input is an HTTPS or loopback origin, not a path or a link', () => {
  for (const bad of ['example.org', 'http://remote.example', 'https://host/api', 'https://user:pass@host',
    'https://host?', 'https://host/#x', 'https://host/..', 'ftp://localhost', 'https://host\\\\other']) {
    assert.throws(() => serverOrigin(bad));
  }
  assert.equal(serverOrigin('http://localhost:8092/'), 'http://localhost:8092');
});

test('verification only sends an authenticated inspection and rejects stale or malformed invitations', async t => {
  const previous = globalThis.fetch;
  t.after(() => { globalThis.fetch = previous; });
  const info = { claimed: false, instance: 'test', details: { Harness: 'Pi' } };
  const replies = [info, { claimed: false, instance: 'legacy' }, { ...info, claimed: true }, { ...info, details: [] }, {}];
  globalThis.fetch = async (url, opts) => {
    assert.equal(url, origin + '/api/invite');
    assert.equal(opts.method, 'GET');
    assert.equal(opts.redirect, 'error');
    assert.equal(opts.credentials, 'omit');
    assert.equal(opts.headers.Authorization, 'Bearer ' + token);
    return Response.json(replies.shift());
  };
  assert.deepEqual(await inspectInvite(origin, token), { instance: info.instance, details: info.details });
  assert.deepEqual(await inspectInvite(origin, token), { instance: 'legacy', details: {} });
  await assert.rejects(inspectInvite(origin, token), { status: 409 });
  await assert.rejects(inspectInvite(origin, token), /Not an invitation/);
  await assert.rejects(inspectInvite(origin, token), /Not an invitation/);
});

test('connected URLs restore independent 256-bit credentials without storage', () => {
  for (const backend of [origin, 'https://host.example:1234', 'http://127.0.0.1:8092']) {
    const { hash, key } = newSession(backend, origin);
    assert.match(key, /^[0-9a-f]{64}$/);
    assert.notEqual(key, newSession(backend, origin).key);
    assert.deepEqual(decodeLink(hash, origin), { backend, key });
    if (backend === origin) assert.equal(hash.length, 46);
  }
});

test('reject malformed fragments, non-origin URLs and insecure remote APIs', () => {
  for (const host of ['http://example.org', 'user@foo', 'host/a', 'foo#fragment']) {
    assert.throws(() => decodeLink(`${invite}.${encode(host)}`, origin));
  }
  for (const hash of ['#i.short', '#s.' + token, '#z.' + token, invite + '.', invite + '.ab.cd']) {
    assert.throws(() => decodeLink(hash, origin));
  }
});

test('request body progress does not confirm delivery before HTTP 201', async t => {
  let xhr;
  globalThis.XMLHttpRequest = class {
    constructor() { xhr = this; this.upload = {}; }
    open(method, url) { assert.equal(method, 'POST'); assert.equal(url, origin + '/api/inbox?name=a%26b'); }
    setRequestHeader(name, value) { assert.equal(name, 'Authorization'); assert.equal(value, 'Bearer key'); }
    send() {}
  };
  t.after(() => { delete globalThis.XMLHttpRequest; });
  const progress = [];
  const done = uploadFile(origin, 'key', { name: 'a&b' }, value => progress.push(value));
  xhr.upload.onprogress({ lengthComputable: true, loaded: 3, total: 10 });
  xhr.upload.onload();
  assert.deepEqual(progress, ['30%', 'Saving…']);
  xhr.status = 502;
  xhr.onload();
  await assert.rejects(done, /502/);
});

test('consume split UTF-8, ignore heartbeats and do not commit an interrupted event', async () => {
  const bytes = new TextEncoder().encode('{"word":"☕"}\n\n{"seq":2}\n{"seq":');
  const body = new ReadableStream({ start(c) {
    for (const byte of bytes) c.enqueue(new Uint8Array([byte]));
    c.close();
  } });
  assert.deepEqual(await Array.fromAsync(records(body)), [{ word: '☕' }, { seq: 2 }]);
});
