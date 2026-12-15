import test from 'node:test';
import assert from 'node:assert/strict';
import { decodeInvite, records, sessionKey } from '../web/protocol.js';

const token = '-'.repeat(43);
const link = backend => '#' + Buffer.from(JSON.stringify([1, backend, token])).toString('base64url');

test('decode only direct origins and generate a separate session credential', () => {
  for (const backend of ['https://host.example', 'http://127.0.0.1:8092']) {
    assert.deepEqual(decodeInvite(link(backend)), { backend, token });
  }
  for (const backend of ['http://example.org', 'https://untrusted@foo', 'file:///', 'https://host/a']) {
    assert.throws(() => decodeInvite(link(backend)));
  }
  assert.match(sessionKey(), /^[0-9a-f]{64}$/);
  assert.notEqual(sessionKey(), sessionKey());
});

test('consume split UTF-8, ignore heartbeats and do not commit an interrupted event', async () => {
  const bytes = new TextEncoder().encode('{"word":"☕"}\n\n{"seq":2}\n{"seq":');
  const body = new ReadableStream({ start(c) {
    for (const byte of bytes) c.enqueue(new Uint8Array([byte]));
    c.close();
  } });
  assert.deepEqual(await Array.fromAsync(records(body)), [{ word: '☕' }, { seq: 2 }]);
});
